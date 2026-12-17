module edge_detector (
    input  wire clk,
    input  wire rst,
    input  wire din,
    output wire rise,
    output wire fall
);
    reg previous;

    always @(posedge clk) begin
        if (rst)
            previous <= 1'b0;
        else
            previous <= din;
    end

    assign rise = din & ~previous;
    assign fall = ~din & previous;
endmodule
