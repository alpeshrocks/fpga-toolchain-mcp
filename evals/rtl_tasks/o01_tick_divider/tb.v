`timescale 1ns / 1ps
module hidden_tb;
    reg     clk = 1'b0;
    reg     rst = 1'b1;
    wire    tick;
    integer errors = 0;
    integer cycle;
    integer ticks = 0;
    integer last = -1;

    tick_divider dut (.clk(clk), .rst(rst), .tick(tick));

    always #5 clk = ~clk;

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        for (cycle = 0; cycle < 1000; cycle = cycle + 1) begin
            #2;
            if (tick === 1'b1) begin
                ticks = ticks + 1;
                if (cycle % 200 != 199) begin
                    $display("FAIL: tick in cycle %0d at t=%0t", cycle, $time);
                    errors = errors + 1;
                end
                if (last >= 0 && cycle - last != 200) begin
                    $display("FAIL: %0d cycles between ticks at t=%0t", cycle - last, $time);
                    errors = errors + 1;
                end
                last = cycle;
            end else if (tick !== 1'b0) begin
                $display("FAIL: tick is %b at t=%0t", tick, $time);
                errors = errors + 1;
            end
            @(posedge clk);
            #1;
        end
        if (ticks != 5) begin
            $display("FAIL: %0d ticks in 1000 cycles, expected 5", ticks);
            errors = errors + 1;
        end
        if (errors == 0) $display("PASS: tick_divider");
        $finish;
    end
endmodule
