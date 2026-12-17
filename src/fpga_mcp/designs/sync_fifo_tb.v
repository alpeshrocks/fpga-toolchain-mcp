`timescale 1ns / 1ps

module sync_fifo_tb;
    localparam WIDTH      = 8;
    localparam ADDR_WIDTH = 3;
    localparam DEPTH      = 1 << ADDR_WIDTH;

    reg                 clk = 1'b0;
    reg                 rst = 1'b1;
    reg                 wr_en = 1'b0;
    reg  [WIDTH-1:0]    wr_data = 8'h00;
    reg                 rd_en = 1'b0;
    wire [WIDTH-1:0]    rd_data;
    wire                full;
    wire                empty;
    wire [ADDR_WIDTH:0] count;
    integer             errors = 0;
    integer             i;

    sync_fifo #(.WIDTH(WIDTH), .ADDR_WIDTH(ADDR_WIDTH)) dut (
        .clk(clk), .rst(rst), .wr_en(wr_en), .wr_data(wr_data),
        .rd_en(rd_en), .rd_data(rd_data), .full(full), .empty(empty), .count(count)
    );

    always #5 clk = ~clk;

    task push(input [WIDTH-1:0] value);
        begin
            @(negedge clk);
            wr_en   = 1'b1;
            wr_data = value;
            @(negedge clk);
            wr_en = 1'b0;
        end
    endtask

    task pop_expect(input [WIDTH-1:0] value);
        begin
            @(negedge clk);
            rd_en = 1'b1;
            @(negedge clk);
            rd_en = 1'b0;
            if (rd_data !== value) begin
                $display("FAIL: popped 0x%02h, expected 0x%02h at t=%0t", rd_data, value, $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        $dumpfile("sync_fifo_tb.vcd");
        $dumpvars(0, sync_fifo_tb);
        repeat (2) @(posedge clk);
        rst = 1'b0;
        @(negedge clk);
        if (empty !== 1'b1 || full !== 1'b0 || count !== 0) begin
            $display("FAIL: flags wrong after reset");
            errors = errors + 1;
        end

        for (i = 0; i < DEPTH; i = i + 1) push(8'h10 + i[7:0]);
        if (full !== 1'b1 || count !== DEPTH) begin
            $display("FAIL: not full after %0d pushes (count=%0d)", DEPTH, count);
            errors = errors + 1;
        end

        // A write while full must be ignored.
        push(8'hEE);
        if (count !== DEPTH) begin
            $display("FAIL: write accepted while full");
            errors = errors + 1;
        end

        for (i = 0; i < DEPTH; i = i + 1) pop_expect(8'h10 + i[7:0]);
        if (empty !== 1'b1) begin
            $display("FAIL: not empty after draining");
            errors = errors + 1;
        end

        // A read while empty must not move the pointers.
        @(negedge clk);
        rd_en = 1'b1;
        @(negedge clk);
        rd_en = 1'b0;
        if (count !== 0 || empty !== 1'b1) begin
            $display("FAIL: read accepted while empty");
            errors = errors + 1;
        end

        // Interleaved traffic that wraps the pointers.
        for (i = 0; i < 20; i = i + 1) begin
            push(8'h80 + i[7:0]);
            pop_expect(8'h80 + i[7:0]);
        end

        if (errors == 0) $display("PASS: sync_fifo_tb");
        else $display("FAIL: sync_fifo_tb with %0d errors", errors);
        $finish;
    end
endmodule
