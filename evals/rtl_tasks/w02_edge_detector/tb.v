`timescale 1ns / 1ps
module hidden_tb;
    reg     clk = 1'b0;
    reg     rst = 1'b1;
    reg     din = 1'b0;
    wire    rise;
    wire    fall;
    integer errors = 0;
    integer i;
    reg [23:0] pattern = 24'b0011_0100_1110_0001_0110_1011;
    reg     last;

    edge_detector dut (.clk(clk), .rst(rst), .din(din), .rise(rise), .fall(fall));

    always #5 clk = ~clk;

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        last = 1'b0;
        for (i = 0; i < 24; i = i + 1) begin
            din = pattern[i];
            #2;
            if (rise !== (din & ~last)) begin
                $display("FAIL: rise=%b with din=%b previous=%b at t=%0t", rise, din, last, $time);
                errors = errors + 1;
            end
            if (fall !== (~din & last)) begin
                $display("FAIL: fall=%b with din=%b previous=%b at t=%0t", fall, din, last, $time);
                errors = errors + 1;
            end
            @(posedge clk);
            #1 last = din;
            if (rise !== 1'b0 || fall !== 1'b0) begin
                $display("FAIL: pulse longer than one cycle at t=%0t", $time);
                errors = errors + 1;
            end
        end
        if (errors == 0) $display("PASS: edge_detector");
        $finish;
    end
endmodule
